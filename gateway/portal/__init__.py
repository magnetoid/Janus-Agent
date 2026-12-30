"""Portal mode: Janus behind another web app, for many signed-in people.

Off unless ``portal.enabled: true`` is in config.yaml. The app (the "portal")
signs a short-lived pass for each person; Janus checks it, keeps each person's
data apart, and hands it to the portal's own MCP server with every tool call.
The portal decides what a person may do. See docs/portal-mode.md.
"""
