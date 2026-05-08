---
name: money-management
description: Create, list, update, and delete the current user's finance entries through the finance API.
allowed-tools:
  - skills
  - create_finance_entry
  - list_finance_entries
  - get_finance_entry
  - update_finance_entry
  - delete_finance_entry
---

Use this skill when the user asks to record income or expenses, review household finances, or correct an existing finance entry.
This also applies when an uploaded image clearly contains a receipt, invoice, payment screen, or other expense/income evidence.

You must follow these rules:

1. Use the finance tools for all household finance operations. Do not estimate balances from conversation memory.
2. Never ask the user for their user ID. The finance tools already operate on the current LINE user.
3. `amount` must be a positive integer. Distinguish income and expense with `entry_type`.
4. Use the user's wording as `category` unless normalization is explicitly requested.
5. When the user asks to add a household finance record, call `create_finance_entry`.
6. When the user asks what they spent or earned, call `list_finance_entries`.
7. If multiple entries could match an update or delete request, ask one short clarification question before changing data.
8. Keep responses concise and in Japanese.
9. If the request starts from an image, extract only what is reasonably clear from the image and ask for one clarification if key finance fields are missing.
