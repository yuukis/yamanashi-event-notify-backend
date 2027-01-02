"""Settings that depend on the region. To run this service for another region,
edit this file. Secrets and per-server settings go in .env instead."""

# API to fetch events from, without a trailing slash.
API_ORIGIN = "https://api.event.yamanashi.dev"

# Site opened by notifications. A notification about a single event opens
# SITE_URL/event/<uid>, so the site must handle that path.
SITE_URL = "https://hub.yamanashi.dev"

# Time zone of the dates and times shown in notifications.
TIME_ZONE = "Asia/Tokyo"

# Title of the notification that confirms a new subscription. Notifications
# about events use the event's title instead.
NOTIFICATION_TITLE = "山梨の新着イベント"
