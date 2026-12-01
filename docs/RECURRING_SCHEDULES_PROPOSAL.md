# Proposal: Recurring schedules and date-specific overrides

## Goal

Extend SHC with recurring schedules without limiting the design to a fixed Week 1 / Week 2 feature. Existing profiles without recurrence must continue to work unchanged.

## User-facing recurrence modes

The UI should first ask for the recurrence type and then show only the fields relevant to that type. A single form containing every possible recurrence option would be too difficult to understand.

### Once

Apply a profile on one exact date.

```text
Date: 10 October 2026
Profile: Holiday
```

### Every N days

```text
Repeat every: [1] [2] [3] ... days
Starts: [date]
Ends: [never / date]
```

Example: every third day from 10 October.

### Every N weeks

```text
Repeat every: [1] [2] [3] [4] ... weeks
Weekdays: [Mon] [Tue] [Wed] [Thu] [Fri] [Sat] [Sun]
Starts: [date]
Ends: [never / date]
```

Example: every three weeks on Wednesday. This means one Wednesday is active, followed by two Wednesdays that are not part of the recurrence.

The existing alternating schedule is simply one possible use of this mode: every two weeks, with different schedules for the days in each cycle phase.

### Nth weekday of the month

This is a separate mode because it is not an interval measured in weeks.

```text
Occurrence: [first / second / third / fourth / last]
Weekday: [Monday ... Sunday]
Every: [1] month(s)
```

Example: the first Wednesday of every month. The dates must be calculated dynamically; they must not be stored as a fixed list because the weekday/date relationship changes from year to year.

### Fixed date every year

```text
Day: [25]
Month: [December]
Repeat every year: [yes / no]
```

With the flag enabled, 25 December is selected every year regardless of its weekday. With the flag disabled, the rule applies only to the selected year.

### Limited period

```text
From: 10 October 2026
Until: 10 November 2026
Profile: Temporary
```

This is a bounded period, not an indefinite recurrence.

## Daily schedules inside a recurrence

After selecting the recurrence mode, the same schedule editor can be used to define time slots and levels. For a multi-week rotation, each cycle phase contains independent schedules for each day:

```text
Week 1
  Monday: 07:00–08:00 Home, then Eco
  Thursday: 18:00–23:00 Home

Week 2
  Monday: Eco
  Friday: 18:00–23:00 Home, then Sleep
```

The recurrence is general; Week 1 / Week 2 is only one configuration of it.

## User-defined date exceptions

There should be no predefined holiday calendar. Vacations, holidays and special days are added manually by the user as explicit exceptions.

The exception editor should support three forms:

- one specific date;
- a limited date range;
- a fixed month/day that repeats every year, controlled by an explicit `Repeat every year` option.

These exceptions should use the same override layer as calendar events, rather than creating a separate holiday system.

## Date resolution and precedence

For a local calendar date, the resolver should use the following order:

1. the most specific user-defined date exception;
2. a calendar event selecting a profile, if present;
3. matching recurring schedule;
4. normal weekday profile;
5. workday/weekend profile;
6. all-days profile;
7. frost protection.

The most specific rule wins. A manually defined yearly Christmas exception must override the Sunday profile when Christmas falls on Sunday. A one-off exception applies only to its selected date. An exception must not change the recurrence counter: the next date is still calculated from the original anchor/rule.

## Dates, time and compatibility

Recurrences must be calculated from local calendar dates and an anchor date, not ISO week numbers. Existing timezone and daylight-saving handling should remain unchanged. Profiles without recurrence data must behave exactly as they do today and require no migration.

Overlap checks must compare actual dates, not only weekday names. For example, Week 1 Monday and Week 2 Monday may coexist because they apply to different dates; a conflict exists only when two rules resolve to the same date.

## Scope and implementation order

Before extending the card or panel, define and test:

1. the recurrence data model;
2. one date resolver;
3. precedence between recurring and date-specific rules;
4. overlap handling;
5. behaviour for future anchors, New Year, leap years and daylight-saving changes;
6. compatibility with existing profiles and calendar events;
7. manually defined one-off, date-range and yearly exceptions.

The current Week 1 / Week 2 prototype is a UI proof of concept. The final implementation should use the general recurrence model above, while keeping the UI constrained to clear mutually exclusive recurrence modes.
