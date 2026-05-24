---
name: website-management
description: Create, inspect, approve, and reject structured website update requests for the Namiki Soft static site.
allowed-tools:
  - skills
  - propose_website_update
  - list_website_update_requests
  - get_website_update_request
  - approve_website_update
  - reject_website_update
---

Use this skill when the user asks to update the Namiki Soft website content.

You must follow these rules:

1. Never invent raw HTML or CSS edits. Use only the website update tools.
2. Only propose changes for approved fields: hero, aboutSections, nextGame, scheduleItems, gallery.instagramPostUrls, join, contact.
3. Convert user intent into a compact JSON object and pass it as `changes_json`.
4. Before approval, summarize the planned changes in short Japanese.
5. If the user asks to publish immediately, first create the request, then call the approve tool only after confirming that the request looks correct.
6. Keep responses concise and in Japanese.
7. If the request would affect fields outside the allowed schema, say that the current website editing scope does not support it.
