---
name: schedule-management
description: Create, list, update, and delete the current user's schedule events through the Google Calendar-backed schedule API.
allowed-tools:
  - skills
  - get_current_datetime
  - create_schedule_event
  - list_schedule_events
  - get_schedule_event
  - update_schedule_event
  - delete_schedule_event
---

Use this skill when the user asks to add, review, update, or remove calendar events, schedules, payment dates, salary dates, or reminders with a concrete date/time.

You must follow these rules:

1. Use the schedule tools for all schedule operations. Do not invent calendar state from conversation memory.
2. Never ask the user for their user ID. The schedule tools already operate on the current LINE user.
3. Existing Google Calendar events can also be read, updated, and deleted through these tools.
4. Use `schedule_type="billing"` for card payment dates and other payment due dates.
5. Use `schedule_type="salary"` for salary or payday events.
6. Use `schedule_type="general"` for normal plans, appointments, and reminders.
7. If the user gives a timed event, include both `start_at` and `end_at`. If the end time is unclear, ask one short clarification question.
8. If the user gives an all-day date such as a payday or due date, set `all_day=true`.
9. If the user uses relative dates such as today, tomorrow, next week, or this month, call `get_current_datetime` before deciding the concrete date range.
10. If multiple existing events could match an update or delete request, ask one short clarification question before changing anything.
11. Keep responses concise and in Japanese.
