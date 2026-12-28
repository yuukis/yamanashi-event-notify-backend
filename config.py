"""Settings that depend on the region. To run this service for another region,
edit this file. Secrets and per-server settings go in .env instead."""

# API to fetch events from, without a trailing slash.
API_ORIGIN = "https://api.event.yamanashi.dev"

# Page opened by notifications that are not about a single event.
SITE_URL = "https://hub.yamanashi.dev"

# Title of every notification.
NOTIFICATION_TITLE = "山梨の新着イベント"
