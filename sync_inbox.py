#!/usr/bin/env python3
"""Standalone Gmail inbox sync entry point -> tracker.json.

Usage:
    python sync_inbox.py
"""

from job_scout import get_gmail_service, sync_inbox_to_tracker

if __name__ == "__main__":
    sync_inbox_to_tracker(get_gmail_service(required=True))
