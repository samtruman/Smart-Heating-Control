"""Services for Smart Heating Control."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    CONF_PROFILE_DAYS,
    CONF_SCHEDULE,
    CONF_SCHEDULE_ROTATION,
    CONF_SCHEDULE_SOURCE,
    DOMAIN,
    OVERRIDE_HOURS_MAX,
    OVERRIDE_HOURS_MIN,
    PRESETS,
    SCHEDULE_INTERNAL,
)
from .engine import KIND_PRESET, KIND_TEMPERATURE, Target
from .schedule import (
    ScheduleError,
    format_schedule,
    normalize_profile_days,
    parse_schedule,
    profiles_to_dict,
    profiles_from_dict,
    validate_profile_days,
)
from .util import to_celsius

if TYPE_CHECKING:
    from .house import House
    from .room import Room

ATTR_ROOM = "room"
ATTR_ENTITY = "entity_id"
ATTR_PRESET = "preset"
ATTR_TEMPERATURE = "temperature"
ATTR_HOURS = "duration_hours"
ATTR_START = "start"
ATTR_END = "end"
ATTR_SCHEDULE = "schedule"
ATTR_PROFILES = "profiles"
ATTR_PROFILE_DAYS = "profile_days"
ATTR_ENTRY = "config_entry_id"

SERVICE_SET_OVERRIDE = "set_override"
SERVICE_CLEAR_OVERRIDE = "clear_override"
SERVICE_SET_VACATION = "set_vacation"
SERVICE_REEVALUATE = "reevaluate"
SERVICE_SET_SCHEDULE = "set_schedule"

ROOM_SELECTOR = {
    vol.Optional(ATTR_ROOM): cv.string,
    vol.Optional(ATTR_ENTITY): cv.entity_ids,
}

SET_OVERRIDE_SCHEMA = vol.Schema(
    {
        **ROOM_SELECTOR,
        vol.Optional(ATTR_PRESET): cv.string,
        vol.Optional(ATTR_TEMPERATURE): vol.Coerce(float),
        vol.Optional(ATTR_HOURS): vol.Coerce(float),
    }
)
CLEAR_OVERRIDE_SCHEMA = vol.Schema({**ROOM_SELECTOR})
SET_VACATION_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTRY): cv.string,
        vol.Optional(ATTR_START): cv.datetime,
        vol.Optional(ATTR_END): cv.datetime,
    }
)
REEVALUATE_SCHEMA = vol.Schema({vol.Optional(ATTR_ENTRY): cv.string})
SET_SCHEDULE_SCHEMA = vol.Schema(
    {
        **ROOM_SELECTOR,
        vol.Optional(ATTR_SCHEDULE): cv.string,
        vol.Optional(ATTR_PROFILES): dict,
        vol.Optional(ATTR_PROFILE_DAYS): dict,
        # Older card versions sent null when rotation was disabled. Accept it
        # here as well as a mapping so a stale cached card cannot reject a
        # normal schedule edit before the handler normalizes it to None.
        vol.Optional(CONF_SCHEDULE_ROTATION): vol.Any(dict, None),
    }
)


def _local(value: datetime | None) -> datetime | None:
    """Naive datetimes are local time (the card sends local time)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_local(value)


def _houses(hass: HomeAssistant) -> list[House]:
    """Every loaded house."""
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]


def _house(hass: HomeAssistant, entry_id: str | None) -> House:
    """The house of a service call (the only one, or the one given)."""
    houses = _houses(hass)
    if entry_id:
        for house in houses:
            if house.entry.entry_id == entry_id:
                return house
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="house_not_found",
            translation_placeholders={"entry": entry_id},
        )
    if len(houses) != 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="house_ambiguous")
    return houses[0]


def _rooms(hass: HomeAssistant, call: ServiceCall, *, required: bool) -> list[Room]:
    """Find rooms by subentry id, name or any of their entities."""
    houses = _houses(hass)
    rooms: list[Room] = []
    wanted = call.data.get(ATTR_ROOM)
    if wanted:
        for house in houses:
            for room in house.rooms.values():
                if wanted in (room.id, room.name) or str(wanted).lower() == room.name.lower():
                    rooms.append(room)
    entity_ids = call.data.get(ATTR_ENTITY) or []
    if entity_ids:
        registry = er.async_get(hass)
        for entity_id in entity_ids:
            entry = registry.async_get(entity_id)
            if entry is None:
                continue
            for house in houses:
                for room in house.rooms.values():
                    if (
                        entry.config_subentry_id == room.id or entity_id in room.climates
                    ) and room not in rooms:
                        rooms.append(room)
    # A room asked for by name or entity must exist, also where none means all.
    if (required or wanted or entity_ids) and not rooms:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="room_not_found")
    if not wanted and not entity_ids and not required:
        rooms = [room for house in houses for room in house.rooms.values()]
    return rooms


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services."""

    async def set_override(call: ServiceCall) -> None:
        """Set a level or a temperature as a manual change."""
        preset = call.data.get(ATTR_PRESET)
        if preset is not None:
            preset = str(preset).strip() or None
        temperature = call.data.get(ATTR_TEMPERATURE)
        hours = call.data.get(ATTR_HOURS)
        if (preset is None) == (temperature is None):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="preset_or_temperature"
            )
        if temperature is not None and not math.isfinite(temperature):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="temperature_invalid"
            )
        if hours is not None and not (
            math.isfinite(hours) and OVERRIDE_HOURS_MIN <= hours <= OVERRIDE_HOURS_MAX
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="duration_invalid",
                translation_placeholders={
                    "min": f"{OVERRIDE_HOURS_MIN:g}",
                    "max": f"{OVERRIDE_HOURS_MAX:g}",
                },
            )
        for room in _rooms(hass, call, required=True):
            if preset is not None:
                role = room.aliases.get(str(preset).lower())
                if role is None:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="unknown_preset",
                        translation_placeholders={"preset": str(preset)},
                    )
                target = Target(KIND_PRESET, preset=role)
            else:
                # Given in the unit of the house; kept in °C.
                celsius = to_celsius(float(temperature), room.house.unit)
                target = Target(KIND_TEMPERATURE, temperature=round(float(celsius), 2))
            await room.async_apply_manual(target, hours)
            await room.house.async_evaluate_or_notify()

    async def clear_override(call: ServiceCall) -> None:
        """Clear the manual changes of the given rooms (all when none is given)."""
        houses: set[House] = set()
        for room in _rooms(hass, call, required=False):
            room.clear_override()
            houses.add(room.house)
        for house in houses:
            await house.async_evaluate_or_notify()

    async def set_vacation(call: ServiceCall) -> None:
        """Set or clear the vacation period."""
        house = _house(hass, call.data.get(ATTR_ENTRY))
        start = call.data.get(ATTR_START)
        end = call.data.get(ATTR_END)
        start = _local(start)
        end = _local(end)
        if start and end and end <= start:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="vacation_order"
            )
        await house.async_set_vacation(start, end)

    async def reevaluate(call: ServiceCall) -> None:
        """Evaluate again now."""
        entry_id = call.data.get(ATTR_ENTRY)
        houses = [_house(hass, entry_id)] if entry_id else _houses(hass)
        for house in houses:
            await house.async_evaluate_or_notify()

    async def set_schedule(call: ServiceCall) -> None:
        """Replace the schedule of rooms with an internal schedule."""
        text = call.data.get(ATTR_SCHEDULE)
        profiles: Any = call.data.get(ATTR_PROFILES)
        if (text is None) == (profiles is None):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedule_or_profiles"
            )
        for room in _rooms(hass, call, required=True):
            if room.config.get(CONF_SCHEDULE_SOURCE, SCHEDULE_INTERNAL) != SCHEDULE_INTERNAL:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="schedule_external"
                )
            valid_names = list(PRESETS) + list(room.preset_names.values())
            rotation_present = CONF_SCHEDULE_ROTATION in call.data
            rotation = call.data.get(CONF_SCHEDULE_ROTATION)
            normalized_rotation = None
            if rotation is not None:
                if not isinstance(rotation, dict) or not rotation.get("enabled"):
                    normalized_rotation = None
                else:
                    try:
                        anchor = date.fromisoformat(str(rotation["anchor"]))
                        weeks = rotation["weeks"]
                        if not isinstance(weeks, dict) or not {"1", "2"}.issubset(weeks):
                            raise ValueError("weeks must contain 1 and 2")
                    except (KeyError, TypeError, ValueError) as err:
                        raise ServiceValidationError("invalid schedule rotation") from err
                    normalized_weeks = {}
                    for week in ("1", "2"):
                        item = weeks[week]
                        if not isinstance(item, dict):
                            raise ServiceValidationError("invalid schedule rotation week")
                        week_profiles = item.get("profiles")
                        week_text = item.get("schedule")
                        try:
                            if week_profiles is not None:
                                parsed_week = profiles_from_dict(week_profiles, valid_names)
                            elif isinstance(week_text, str):
                                parsed_week = parse_schedule(week_text, valid_names)
                            else:
                                raise ScheduleError("missing schedule")
                            week_days = item.get("profile_days")
                            week_days = (
                                validate_profile_days(week_days, parsed_week)
                                if week_days is not None
                                else None
                            )
                        except (ScheduleError, KeyError, TypeError, AttributeError) as err:
                            raise ServiceValidationError(
                                f"invalid schedule rotation week {week}"
                            ) from err
                        normalized_weeks[week] = {
                            "schedule": format_schedule(parsed_week),
                            "profiles": profiles_to_dict(parsed_week),
                            "profile_days": week_days,
                        }
                    normalized_rotation = {
                        "enabled": True,
                        "anchor": anchor.isoformat(),
                        "weeks": normalized_weeks,
                    }
            try:
                if profiles is not None:
                    parsed = profiles_from_dict(profiles, valid_names)
                else:
                    parsed = parse_schedule(str(text), valid_names)
            except (ScheduleError, KeyError, TypeError, AttributeError) as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_schedule",
                    translation_placeholders={"error": str(err)},
                ) from err
            days: Any = call.data.get(ATTR_PROFILE_DAYS)
            try:
                if days is not None:
                    days = validate_profile_days(days, parsed)
                else:
                    # Without new days the profiles keep theirs (a new one is off).
                    saved = room.config.get(CONF_PROFILE_DAYS)
                    days = normalize_profile_days(saved, parsed) if saved is not None else None
            except ScheduleError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_schedule",
                    translation_placeholders={"error": str(err)},
                ) from err
            entry = room.house.entry
            subentry = entry.subentries[room.id]
            updated = {
                **subentry.data,
                CONF_SCHEDULE: format_schedule(parsed),
                CONF_PROFILE_DAYS: days,
            }
            if rotation_present:
                updated[CONF_SCHEDULE_ROTATION] = normalized_rotation
            hass.config_entries.async_update_subentry(
                entry,
                subentry,
                data=updated,
            )
            # The update listener applies the new schedule without a reload.

    hass.services.async_register(DOMAIN, SERVICE_SET_OVERRIDE, set_override, SET_OVERRIDE_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_CLEAR_OVERRIDE, clear_override, CLEAR_OVERRIDE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_SET_VACATION, set_vacation, SET_VACATION_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REEVALUATE, reevaluate, REEVALUATE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_SCHEDULE, set_schedule, SET_SCHEDULE_SCHEMA)
