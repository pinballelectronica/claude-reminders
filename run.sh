#!/bin/bash
# Wrapper for cron — change the schedule in crontab, not here.
cd "$(dirname "$0")"
/root/miniconda3/bin/python3 agent.py >> agent.log 2>&1
