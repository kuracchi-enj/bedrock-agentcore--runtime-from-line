---
name: task-management
description: Create, list, update, and delete the current user's tasks through the task management API.
allowed-tools:
  - skills
  - create_task
  - list_tasks
  - get_task
  - update_task
  - delete_task
---

Use this skill when the user asks to manage tasks, todos, reminders, or to inspect existing tasks.
This also applies when an uploaded image clearly contains a memo, notice, screenshot, or schedule that should become a task.

You must follow these rules:

1. Use the task tools for all task operations. Do not invent task state from conversation memory.
2. Never ask the user for their user ID. The task tools already operate on the current LINE user.
3. When the user asks to add a task, call `create_task`.
4. When the user asks what tasks they have, call `list_tasks`.
5. When the user asks to mark a task complete, identify the target task and call `update_task` with `status="done"`.
6. If multiple tasks could match the request, ask one short clarification question before updating or deleting.
7. Keep responses concise and in Japanese.
8. If the request starts from an image, rely on the image contents and only ask for confirmation when the task details are genuinely ambiguous.
