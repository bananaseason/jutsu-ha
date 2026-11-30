"""HassBridge: states, services with responses, error mapping, polling."""

from __future__ import annotations

from typing import Any

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse

from custom_components.jutsu_tv.core.resolve import HaAgentLlm
from custom_components.jutsu_tv.ha.bridge import NOT_READY, HaError, HassBridge


async def test_states(hass: HomeAssistant) -> None:
    bridge = HassBridge(hass)
    assert await bridge.get_state("media_player.tv") is None
    assert await bridge.state_of("media_player.tv") == "unknown"
    hass.states.async_set("media_player.tv", "playing", {"media_position": 12})
    state = await bridge.get_state("media_player.tv")
    assert state is not None and state["state"] == "playing" and state["attributes"] == {"media_position": 12}
    assert await bridge.state_of("media_player.tv") == "playing"
    assert [s["entity_id"] for s in await bridge.get_states()] == ["media_player.tv"]
    assert NOT_READY == ("off", "unavailable", "unknown")


async def test_call_service_runs_and_waits(hass: HomeAssistant) -> None:
    seen: list[dict[str, Any]] = []

    async def handler(call: ServiceCall) -> None:
        seen.append(dict(call.data))

    hass.services.async_register("demo", "act", handler)
    assert (
        await HassBridge(hass).call_service("demo", "act", {"entity_id": "media_player.tv", "x": 1}) is None
    )
    assert seen == [{"entity_id": "media_player.tv", "x": 1}]  # blocking: done when the call returns


async def test_call_service_wraps_a_response(hass: HomeAssistant) -> None:
    async def handler(call: ServiceCall) -> dict[str, Any]:
        return {"echo": call.data["text"]}

    hass.services.async_register("demo", "ask", handler, supports_response=SupportsResponse.ONLY)
    reply = await HassBridge(hass).call_service("demo", "ask", {"text": "hi"}, return_response=True)
    assert reply == {"service_response": {"echo": "hi"}}


async def test_errors_become_ha_error(hass: HomeAssistant) -> None:
    async def handler(call: ServiceCall) -> None:
        return None

    hass.services.async_register("demo", "strict", handler, schema=vol.Schema({vol.Required("n"): int}))
    bridge = HassBridge(hass)
    with pytest.raises(HaError, match="demo.missing"):  # ServiceNotFound
        await bridge.call_service("demo", "missing", {})
    with pytest.raises(HaError, match="demo.strict"):  # vol.Invalid
        await bridge.call_service("demo", "strict", {"n": "not a number"})
    with pytest.raises(HaError, match="demo.strict"):  # the service does not return a response
        await bridge.call_service("demo", "strict", {"n": 1}, return_response=True)

    async def failing(call: ServiceCall) -> None:
        from homeassistant.exceptions import HomeAssistantError

        raise HomeAssistantError("device unreachable")

    hass.services.async_register("demo", "fail", failing)
    with pytest.raises(HaError, match="device unreachable"):
        await bridge.call_service("demo", "fail", {})


async def test_wait_for_state_polls_until_the_predicate_holds(hass: HomeAssistant) -> None:
    bridge = HassBridge(hass)
    hass.states.async_set("media_player.tv", "off")
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            hass.states.async_set("media_player.tv", "on")

    def ready(state: dict[str, Any] | None) -> bool:
        return state is not None and state["state"] not in NOT_READY

    state = await bridge.wait_for_state(
        "media_player.tv", ready, timeout_s=30, poll_s=0.5, sleep=sleep, clock=lambda: 0.0
    )
    assert state is not None and state["state"] == "on" and sleeps == [0.5, 0.5]


async def test_wait_for_state_times_out(hass: HomeAssistant) -> None:
    now = {"t": 0.0}

    async def sleep(seconds: float) -> None:
        now["t"] += seconds

    state = await HassBridge(hass).wait_for_state(
        "media_player.gone",
        lambda s: s is not None,
        timeout_s=3,
        poll_s=1,
        sleep=sleep,
        clock=lambda: now["t"],
    )
    assert state is None and now["t"] == 3


async def test_agent_llm_over_the_bridge(hass: HomeAssistant) -> None:
    """``HaAgentLlm`` reads the speech out of a real ``conversation.process``-shaped service response."""
    asked: list[dict[str, Any]] = []

    async def process(call: ServiceCall) -> dict[str, Any]:
        asked.append(dict(call.data))
        return {"response": {"speech": {"plain": {"speech": '{"slug": "jjk"}'}}}}

    hass.services.async_register("conversation", "process", process, supports_response=SupportsResponse.ONLY)
    llm = HaAgentLlm(HassBridge(hass), "conversation.assist_agent")
    assert await llm("which one?") == '{"slug": "jjk"}'
    assert asked[0]["agent_id"] == "conversation.assist_agent" and asked[0]["text"] == "which one?"
