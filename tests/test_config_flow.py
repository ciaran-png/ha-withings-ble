"""Setting up a watch or a cuff, by its card or by hand, and giving it a new key."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.withings_ble.beacon import SERVICE_DATA_UUID
from custom_components.withings_ble.const import DOMAIN, KEY_URL
from custom_components.withings_ble.coordinator import storage
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import EVENT_DATA_ENTRY_FLOW_PROGRESSED
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .helpers import (
    HOUR,
    MINUTE,
    Clock,
    MockConfigEntry,
    async_fire_time_changed,
    example,
)
from .simulated_devices import (
    KEY,
    MAKER,
    OTHER_KEY,
    SimulatedAdapter,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
    Taken,
    heart_rate,
    moved,
)

type SetUp = Callable[[SimulatedDevice], Awaitable[MockConfigEntry]]
type Result = dict[str, Any]


def second_watch(**more: Any) -> SimulatedWatch:
    """Return another watch, with another key."""
    return SimulatedWatch(
        mac="02:00:00:00:00:03",
        address="42:00:00:00:00:03",
        key=OTHER_KEY,
        **more,
    )


async def settle(hass: HomeAssistant) -> None:
    """Let everything that was started come to its end."""
    await hass.async_block_till_done(wait_background_tasks=True)


def cards(hass: HomeAssistant) -> list[str]:
    """Return what is offered under Discovered."""
    return [
        flow["context"]["title_placeholders"]["name"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == "bluetooth"
    ]


async def open_card(hass: HomeAssistant) -> Result:
    """Click on the only card."""
    await settle(hass)
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    form: Any = await hass.config_entries.flow.async_configure(flow["flow_id"])
    return form


async def begin(hass: HomeAssistant, model: str) -> Result:
    """Press Add device, and choose a watch or a cuff."""
    flow: Any = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["type"] == "menu"
    assert flow["menu_options"] == ["watch", "cuff"]
    return await answer(hass, flow, next_step_id=model)


async def begin_again(
    hass: HomeAssistant, entry: MockConfigEntry, source: str = SOURCE_RECONFIGURE
) -> Result:
    """Choose Reconfigure in the menu of a device."""
    flow: Any = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": entry.entry_id},
        data=entry.data if source == SOURCE_REAUTH else None,
    )
    return flow


async def check(hass: HomeAssistant, flow: Result, **answers: Any) -> Result:
    """Fill in a form, and look at the window while the key is being checked."""
    window: Any = await hass.config_entries.flow.async_configure(
        flow["flow_id"], answers
    )
    assert (window["type"], window["step_id"]) == ("progress", "checking")
    return window


async def answer(hass: HomeAssistant, flow: Result, **answers: Any) -> Result:
    """Fill in a form. If something is going on after that, wait for its end."""
    configure = hass.config_entries.flow.async_configure
    news = asyncio.Event()
    stop = hass.bus.async_listen(
        EVENT_DATA_ENTRY_FLOW_PROGRESSED,
        callback(lambda _: news.set()),
        callback(lambda data: data["flow_id"] == flow["flow_id"]),
    )
    result: Any = await configure(flow["flow_id"], answers)
    while result["type"] == "progress":
        # As the browser does.
        await news.wait()
        news.clear()
        result = await configure(flow["flow_id"])
    stop()
    return result


# New devices


async def test_a_watch_from_its_card(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, clock: Clock
) -> None:
    """One key, and everything is there."""
    now = int(clock.time())
    watch.records = {"heart_rate": [heart_rate(now - 60, 61)]}
    adapter.hear(watch)
    form = await open_card(hass)
    assert (form["type"], form["step_id"], form["errors"]) == ("form", "key", {})
    assert form["description_placeholders"]["name"] == "ScanWatch 2"
    assert form["description_placeholders"]["key_url"] == KEY_URL
    # Nobody has connected to it so far.
    assert watch.visits == 0

    done = await answer(hass, form, key=f" {KEY} ")
    assert (done["type"], done["title"]) == ("create_entry", "ScanWatch 2")
    entry = done["result"]
    assert entry.unique_id == "02:00:00:00:00:01"
    assert dict(entry.data) == {"key": KEY, "model": 94}
    assert not entry.options
    await settle(hass)
    state = hass.states.get("sensor.scanwatch_2_heart_rate")
    assert state
    assert state.state == "61"
    adapter.hear(watch)
    await settle(hass)
    assert watch.visits == 1
    assert cards(hass) == []


async def test_a_watch_by_hand(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    form = await begin(hass, "watch")
    assert form["step_id"] == "key"
    hass.loop.call_later(0.1, adapter.hear, watch)
    done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"
    await settle(hass)
    assert watch.visits == 1
    # Its card is gone, too.
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("card", [True, False])
async def test_a_cuff(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    clock: Clock,
    card: bool,
) -> None:
    """It is asked for a reading, because it sleeps until then."""
    cuff.readings = [Taken(int(clock.time()) - 60, 7001, 123, 45, 67)]
    if card:
        adapter.hear(cuff)
        form = await open_card(hass)
    else:
        form = await begin(hass, "cuff")
    assert form["description_placeholders"]["name"] == "BPM Connect"
    form = await answer(hass, form, key=KEY)
    assert (form["step_id"], form["errors"]) == ("wait_cuff", {})
    assert cuff.visits == 0
    clock.forward(MINUTE)
    hass.loop.call_later(0.05, adapter.hear, cuff)
    done = await answer(hass, form)
    assert (done["type"], done["title"]) == ("create_entry", "BPM Connect")
    assert done["result"].unique_id == "02:00:00:00:00:02"
    assert dict(done["result"].data) == {"key": KEY, "model": 45}
    await settle(hass)
    state = hass.states.get("sensor.bpm_connect_systolic_blood_pressure")
    assert state
    assert state.state == "123"
    assert cuff.visits == 1


@pytest.mark.usefixtures("impatient")
async def test_a_cuff_that_was_heard_before(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, clock: Clock
) -> None:
    """After some seconds it sleeps, and there is no use in trying."""
    adapter.hear(cuff)
    form = await answer(hass, await open_card(hass), key=KEY)
    clock.forward(11)
    form = await answer(hass, form)
    assert (form["step_id"], form["errors"]) == ("wait_cuff", {"base": "not_heard"})
    assert cuff.visits == 0


async def test_without_bluetooth(
    hass: HomeAssistant, enable_custom_integrations: None, mock_bluetooth: None
) -> None:
    flow: Any = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert (flow["type"], flow["reason"]) == ("abort", "no_bluetooth")


@pytest.mark.parametrize(
    "wrong",
    [KEY[1:], KEY + "0", "with a space", "é" * 32, " ", f"{KEY}:", f"{KEY} {KEY}"],
)
async def test_what_is_not_a_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, wrong: str
) -> None:
    adapter.hear(watch)
    form = await answer(hass, await open_card(hass), key=wrong)
    assert (form["step_id"], form["errors"]) == ("key", {"key": "invalid_key"})
    # It is not sent back to the browser.
    (field,) = form["data_schema"].schema
    assert field.description is None
    assert watch.visits == 0
    done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"


@pytest.mark.usefixtures("impatient")
async def test_the_key_of_another_watch(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    adapter.hear(watch)
    form = await answer(hass, await open_card(hass), key=OTHER_KEY)
    assert (form["step_id"], form["errors"]) == ("key", {"key": "no_match"})
    # The watch does not even notice.
    assert watch.visits == 0
    done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"


@pytest.mark.usefixtures("impatient")
async def test_somebody_elses_watch_is_heard_first(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    """That says nothing about the key. The right watch may come minutes later."""
    adapter.hear(second_watch())
    form = await open_card(hass)

    def later() -> None:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=170))
        hass.loop.call_soon(adapter.hear, watch)

    hass.loop.call_later(0.05, later)
    with patch("custom_components.withings_ble.config_flow.PATIENCE", 180):
        done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"
    assert done["result"].unique_id == watch.mac


async def test_a_key_that_the_watch_refuses(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    """It looks right from outside. Only signing in tells."""
    adapter.hear(watch)
    form = await answer(hass, await open_card(hass), key=f"{OTHER_KEY}:{KEY}")
    assert (form["step_id"], form["errors"]) == ("key", {"key": "wrong_key"})
    assert watch.visits == 1
    done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"


@pytest.mark.parametrize("between", [":", ": ", " : "])
async def test_two_keys(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, between: str
) -> None:
    watch.key = OTHER_KEY
    packet = SimulatedWatch(key=KEY).packet()
    with patch.object(watch, "packet", lambda: packet):
        adapter.hear(watch)
        two = OTHER_KEY + between + KEY
        done = await answer(hass, await open_card(hass), key=two)
    assert done["type"] == "create_entry"
    assert done["result"].data["key"] == f"{OTHER_KEY}:{KEY}"


async def test_the_same_key_twice(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    adapter.hear(watch)
    done = await answer(hass, await open_card(hass), key=f"{KEY}:{KEY}")
    assert done["result"].data["key"] == KEY


async def test_a_device_that_only_pretends(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    watch.pretends = True
    adapter.hear(watch)
    form = await answer(hass, await open_card(hass), key=KEY)
    assert (form["step_id"], form["errors"]) == ("key", {"key": "wrong_key"})


@pytest.mark.usefixtures("impatient")
async def test_a_watch_that_is_not_heard(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    form = await answer(hass, await begin(hass, "watch"), key=KEY)
    assert (form["step_id"], form["errors"]) == ("wait_watch", {"base": "not_heard"})
    adapter.hear(watch)
    done = await answer(hass, form)
    assert done["type"] == "create_entry"


@pytest.mark.usefixtures("impatient")
@pytest.mark.parametrize(
    ("more", "error"),
    [
        ({"set_up": False}, "setup_mode"),
        ({"needs_pairing": True}, "needs_pairing"),
        ({"uuids": ()}, "needs_pairing"),
        ({"unreachable": True}, "not_reached"),
        ({"silent": True}, "not_reached"),
        ({"refuses": {"proof": (-1, 1)}}, "not_reached"),
    ],
)
async def test_what_goes_wrong_at_the_first_visit(
    hass: HomeAssistant, adapter: SimulatedAdapter, more: dict[str, Any], error: str
) -> None:
    watch = SimulatedWatch(**more)
    adapter.hear(watch)
    form = await answer(hass, await open_card(hass), key=KEY)
    assert (form["step_id"], form["errors"]) == ("wait_watch", {"base": error})
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_something_that_nobody_has_thought_of(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The window says so instead of waiting without an end, and the log has more."""
    adapter.hear(watch)
    form = await open_card(hass)
    for where in ("visit._read_watch", "config_flow.async_visit"):
        with patch(f"custom_components.withings_ble.{where}", side_effect=IndexError):
            after = await answer(hass, form, key=KEY)
            if after["type"] == "create_entry":
                # The key is right. The rest is up to the next visit.
                await settle(hass)
                await hass.config_entries.async_remove(after["result"].entry_id)
                form = await begin(hass, "watch")
            else:
                assert after["step_id"] == "wait_watch"
                assert after["errors"] == {"base": "unknown"}
                form = after
        errors = [each for each in caplog.records if each.levelno == logging.ERROR]
        assert [each.name for each in errors] == [
            f"custom_components.withings_ble.{where.partition('.')[0]}"
        ]
        assert errors[0].exc_info
        caplog.clear()
    done = await answer(hass, form)
    assert done["type"] == "create_entry"


async def test_a_clock_that_starts_in_1970(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, clock: Clock
) -> None:
    """A small computer has no clock until it is connected to the internet."""
    clock.forward(1000 - clock.time())
    adapter.hear(watch)
    done = await answer(hass, await open_card(hass), key=KEY)
    assert done["type"] == "create_entry"
    assert {start for _, start in watch.asked_from} == {0}
    await settle(hass)


@pytest.mark.usefixtures("impatient")
async def test_a_setup_that_fails_leaves_a_trace(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Before a device is set up, the log is all that there is for a report."""
    for name, level in example(1)["data"].items():
        caplog.set_level(level.upper(), name)

    def lines() -> list[str]:
        found = [
            each.getMessage()
            for each in caplog.records
            if each.name.startswith("custom_components.withings_ble")
        ]
        caplog.clear()
        for secret in (watch.mac, watch.address, KEY, OTHER_KEY, "02:00", "Bedroom"):
            assert secret not in " ".join(found)
        return found

    form = await answer(hass, await begin(hass, "watch"), key=KEY)
    assert lines() == ["Heard no ScanWatch 2 with this key. In the air: []"]
    # Another model, and one that has no service data
    adapter.hear_packet(
        "42:00:00:00:00:07", service_data={SERVICE_DATA_UUID: b"\x10\x5d\x11\1"}
    )
    adapter.hear_packet("42:00:00:00:00:08", manufacturer_data={MAKER: b"\1"})
    other = second_watch()
    for _ in range(2):
        adapter.hear(other)
    waiting = SimulatedWatch(address="42:00:00:00:00:06", set_up=False)
    adapter.hear(waiting)
    await settle(hass)
    assert sorted(lines()) == [
        "Not supported: ['105d, -60 dBm']",
        "Not supported: ['no service data, -60 dBm']",
    ]
    form = await answer(hass, form)
    assert (form["step_id"], form["errors"]) == ("wait_watch", {"base": "setup_mode"})
    heard = lines()
    assert sorted(heard[:2]) == [
        "Heard a ScanWatch 2: no_match",
        "Heard a ScanWatch 2: setup_mode",
    ]
    assert heard[2].startswith("Heard no ScanWatch 2 with this key. In the air: ")
    for each in ("105e", "105d", "no service data"):
        assert f"'{each}, -60 dBm'" in heard[2]
    watch.unreachable = True
    adapter.hear(watch)
    form = await answer(hass, form)
    assert form["errors"] == {"base": "not_reached"}
    assert lines()[-2:] == [
        "Heard a ScanWatch 2: it has this key",
        (
            "Visited a ScanWatch 2. Key accepted: False, complete: False, not read: {},"
            " error: NotReachedError('BleakConnectionError')"
        ),
    ]


async def test_a_device_in_setup_mode_that_looks_ready(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    packet = watch.packet()
    watch.set_up = False
    with patch.object(watch, "packet", lambda: packet):
        adapter.hear(watch)
        form = await answer(hass, await open_card(hass), key=KEY)
    assert form["errors"] == {"base": "setup_mode"}
    assert [each[1:3].hex() for each in watch.received] == ["0101"]


async def test_the_first_read_breaks_off(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, clock: Clock
) -> None:
    """The key is right, so the rest can wait."""
    now = int(clock.time())
    watch.records = {"movement": [moved(now - i * 60) for i in range(1, 200)]}
    watch.breaks_after = 6
    adapter.hear(watch)
    done = await answer(hass, await open_card(hass), key=KEY)
    assert done["type"] == "create_entry"
    await settle(hass)
    entry = done["result"]
    assert entry.runtime_data.data.last_read is None
    watch.breaks_after = None
    clock.forward(16 * MINUTE)
    adapter.hear(watch)
    await settle(hass)
    assert entry.runtime_data.data.last_read == clock.time()


# What is offered


async def test_one_card_for_each_model(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, cuff: Any
) -> None:
    """Nothing tells unknown watches apart, and they change their address."""
    for address in ("42:00:00:00:00:01", "42:00:00:00:00:11", "42:00:00:00:00:21"):
        watch.address = address
        adapter.hear(watch)
        adapter.hear(second_watch())
        await settle(hass)
        assert cards(hass) == ["ScanWatch 2"]
    adapter.hear(cuff)
    await settle(hass)
    assert sorted(cards(hass)) == ["BPM Connect", "ScanWatch 2"]


async def test_an_open_card_stays(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    adapter.hear(watch)
    form = await open_card(hass)
    watch.address = "42:00:00:00:00:11"
    adapter.hear(watch)
    await settle(hass)
    done = await answer(hass, form, key=KEY)
    assert done["type"] == "create_entry"


async def test_an_ignored_card_stays_away(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    adapter.hear(watch)
    await settle(hass)
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IGNORE},
        data={"unique_id": "model_94", "title": "ScanWatch 2"},
    )
    await settle(hass)
    assert cards(hass) == []
    watch.address = "42:00:00:00:00:11"
    adapter.hear(watch)
    await settle(hass)
    assert cards(hass) == []
    # It can still be added by hand.
    done = await answer(hass, await begin(hass, "watch"), key=KEY)
    assert done["type"] == "create_entry"


async def test_no_card_for_what_is_set_up(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    cuff: SimulatedCuff,
    set_up: SetUp,
) -> None:
    await set_up(watch)
    await set_up(cuff)
    for address in ("42:00:00:00:00:01", "42:00:00:00:00:11"):
        watch.address = address
        adapter.hear(watch)
        adapter.hear(cuff)
        await settle(hass)
    # A cuff that is in the set-up mode does not say which one it is.
    cuff.set_up = False
    cuff.address = "42:00:00:00:00:12"
    adapter.hear(cuff)
    await settle(hass)
    assert not hass.config_entries.flow.async_progress()
    # Somebody else's
    adapter.hear(second_watch())
    await settle(hass)
    assert cards(hass) == ["ScanWatch 2"]


async def test_no_card_for_other_devices(
    hass: HomeAssistant, adapter: SimulatedAdapter
) -> None:
    adapter.hear_packet(
        "42:00:00:00:00:09",
        "Body Smart",
        ["00000020-5749-5448-0013-020000000009"],
        manufacturer_data={MAKER: b"\1\2\3\4"},
    )
    adapter.hear_packet("42:00:00:00:00:08", "BPM Connected")
    await settle(hass)
    assert not hass.config_entries.flow.async_progress()


async def test_two_watches(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    """The second one is not mixed up with the first, and not kept waiting by it."""
    adapter.hear(watch)
    done = await answer(hass, await open_card(hass), key=KEY)
    first = done["result"]
    await settle(hass)

    second = second_watch()
    form = await begin(hass, "watch")
    adapter.hear(watch)
    hass.loop.call_later(0.15, adapter.hear, second)
    done = await answer(hass, form, key=OTHER_KEY)
    assert done["type"] == "create_entry"
    assert done["result"].unique_id == "02:00:00:00:00:03"
    await settle(hass)
    assert (watch.visits, second.visits) == (1, 1)
    # Its own card is open until somebody looks at it again.
    assert first.runtime_data.visits == 0


async def test_two_windows_for_two_watches(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, clock: Clock
) -> None:
    """The key of one is being checked, and the other one is added meanwhile."""
    adapter.hear(watch)
    card = await open_card(hass)
    # It is out of range for a while.
    clock.forward(3 * MINUTE)
    await check(hass, card, key=KEY)
    second = second_watch()
    adapter.hear(second)
    done = await answer(hass, await begin(hass, "watch"), key=OTHER_KEY)
    assert done["result"].unique_id == second.mac
    adapter.hear(watch)
    done = await answer(hass, card)
    assert (done["type"], done["result"].unique_id) == ("create_entry", watch.mac)


async def test_added_while_nothing_can_be_saved(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch
) -> None:
    """Home Assistant 2027.1 raises the error. Earlier releases only log it."""
    adapter.hear(watch)
    form = await begin(hass, "watch")
    no_space = WriteError("No space left on device")
    with patch.object(Store, "_async_write_data", side_effect=no_space):
        done = await answer(hass, form, key=KEY)
    assert (done["type"], done["result"].unique_id) == ("create_entry", watch.mac)


async def test_a_removed_device_is_offered_again(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    hass_storage: dict[str, Any],
) -> None:
    entry = await set_up(watch)
    adapter.hear(watch)
    await settle(hass)
    await storage(hass, watch.mac).async_save({"a": 1})
    assert [key for key in hass_storage if key.startswith(DOMAIN)]
    # Its name does not give the address away.
    assert not [key for key in hass_storage if "02:00" in key]
    await hass.config_entries.async_remove(entry.entry_id)
    await settle(hass)
    assert not [key for key in hass_storage if key.startswith(DOMAIN)]
    assert cards(hass) == ["ScanWatch 2"]


# A device that is set up already


async def test_the_same_device_again(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    entry = await set_up(watch)
    adapter.hear(watch)
    await settle(hass)
    done = await answer(hass, await begin(hass, "watch"), key=KEY)
    assert (done["type"], done["reason"]) == ("abort", "already_configured")
    await settle(hass)
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


async def test_the_same_watch_with_a_new_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    """It was removed from the Withings app and added again. Its card is back."""
    entry = await set_up(watch)
    adapter.hear(watch)
    await settle(hass)
    watch.key = OTHER_KEY
    watch.address = "42:00:00:00:00:11"
    adapter.hear(watch)
    done = await answer(hass, await open_card(hass), key=OTHER_KEY)
    assert (done["type"], done["reason"]) == ("abort", "already_configured")
    await settle(hass)
    assert entry.data["key"] == OTHER_KEY
    assert entry.runtime_data.data.last_read
    assert not hass.config_entries.flow.async_progress()


async def test_the_same_cuff_with_a_new_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Whoever adds it again instead of answering the question gets there, too."""
    entry = await set_up(cuff)
    cuff.key = OTHER_KEY
    for _ in range(2):
        adapter.hear(cuff)
        await settle(hass)
        clock.forward(HOUR)
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    form = await answer(hass, await begin(hass, "cuff"), key=OTHER_KEY)
    adapter.hear(cuff)
    done = await answer(hass, form)
    assert done["reason"] == "already_configured"
    await settle(hass)
    assert entry.data["key"] == OTHER_KEY
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    ("source", "step", "reason"),
    [
        (SOURCE_RECONFIGURE, "reconfigure", "reconfigure_successful"),
        (SOURCE_REAUTH, "reauth_confirm", "reauth_successful"),
    ],
)
async def test_a_new_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    source: str,
    step: str,
    reason: str,
) -> None:
    now = int(clock.time())
    watch.records = {"heart_rate": [heart_rate(now - 60, 61)]}
    entry = await set_up(watch)
    adapter.hear(watch)
    await settle(hass)
    watch.key = OTHER_KEY
    form = await begin_again(hass, entry, source)
    assert (form["step_id"], form["errors"]) == (step, {})
    assert form["description_placeholders"]["name"] == "ScanWatch 2"

    # The old one, and nobody around
    form = await answer(hass, form, key=KEY)
    adapter.hear(watch)
    if form["step_id"] == "wait_watch":
        form = await answer(hass, form)
    assert (form["step_id"], form["errors"]) == (step, {"key": "wrong_key"})

    done = await answer(hass, form, key=OTHER_KEY)
    assert (done["type"], done["reason"]) == ("abort", reason)
    await settle(hass)
    assert dict(entry.data) == {"key": OTHER_KEY, "model": 94}
    # It goes on where the last visit stopped.
    data = entry.runtime_data.data
    assert data.marks == {"heart_rate": now - 60}
    assert data.last_read == clock.time()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.usefixtures("impatient")
async def test_the_wrong_key_for_a_watch_that_has_the_right_one(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    entry = await set_up(watch)
    adapter.hear(watch)
    await settle(hass)
    form = await answer(hass, await begin_again(hass, entry), key=OTHER_KEY)
    assert (form["step_id"], form["errors"]) == ("reconfigure", {"key": "no_match"})
    assert entry.data["key"] == KEY


async def test_the_key_of_another_own_watch(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    entry = await set_up(watch)
    other = second_watch()
    adapter.hear(other)
    form = await answer(hass, await begin_again(hass, entry), key=OTHER_KEY)
    assert (form["step_id"], form["errors"]) == ("reconfigure", {"key": "other_device"})
    # It was not shown that somebody knows its key.
    assert [each[1:3].hex() for each in other.received] == ["0101"]
    assert entry.data["key"] == KEY


async def test_a_new_key_for_a_cuff(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, set_up: SetUp
) -> None:
    entry = await set_up(cuff)
    cuff.key = OTHER_KEY
    form = await answer(hass, await begin_again(hass, entry), key=OTHER_KEY)
    assert form["step_id"] == "wait_cuff"
    # Somebody else's cuff
    adapter.hear(SimulatedCuff(mac="02:00:00:00:00:07", address="42:00:00:00:00:07"))
    hass.loop.call_later(0.01, adapter.hear, cuff)
    done = await answer(hass, form)
    assert done["reason"] == "reconfigure_successful"
    await settle(hass)
    assert entry.data["key"] == OTHER_KEY


async def test_the_setup_has_the_device_for_itself(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    entry = await set_up(watch)
    form = await begin_again(hass, entry)
    configure = hass.config_entries.flow.async_configure
    # It has the other key, so the setup goes on waiting for the right one.
    result: Any = await configure(form["flow_id"], {"key": OTHER_KEY})
    assert result["type"] == "progress"
    adapter.hear(watch)
    assert watch.visits == 0
    # There is a second window, and somebody closes them one after the other.
    second = await begin_again(hass, entry)
    await check(hass, second, key=OTHER_KEY)
    for window, visits in ((form, 0), (second, 1)):
        hass.config_entries.flow.async_abort(window["flow_id"])
        await asyncio.sleep(0.01)
        adapter.hear(watch)
        await asyncio.sleep(0.01)
        assert watch.visits == visits
    await settle(hass)
    assert entry.data["key"] == KEY


async def test_a_device_that_is_removed_during_the_check(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    entry = await set_up(watch)
    form = await check(hass, await begin_again(hass, entry), key=OTHER_KEY)
    await hass.config_entries.async_remove(entry.entry_id)
    watch.key = OTHER_KEY
    adapter.hear(watch)
    done = await answer(hass, form)
    assert (done["type"], done["reason"]) == ("abort", "entry_removed")
    await settle(hass)
    assert not hass.config_entries.async_entries(DOMAIN)
