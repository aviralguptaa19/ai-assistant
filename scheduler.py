"""Runs the morning brief every day at BRIEF_HOUR:BRIEF_MINUTE (default 09:00 local).

Keep it running in a terminal:   python scheduler.py
(Alternative that survives closed terminals / sleep: see launchd/ in the README.)
"""
import asyncio
import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from assistant import brief
from assistant.config import BRIEF_HOUR, BRIEF_MINUTE, TIMEZONE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scheduler")


def job():
    log.info("Building morning brief...")
    try:
        asyncio.run(brief.run(send=True))
        log.info("Brief sent.")
    except Exception:
        log.exception("Brief failed")


if __name__ == "__main__":
    sched = BlockingScheduler(timezone=TIMEZONE)
    # misfire_grace_time: if the laptop was asleep at 9:00, still run when it wakes (within 3h).
    sched.add_job(job, CronTrigger(hour=BRIEF_HOUR, minute=BRIEF_MINUTE, timezone=TIMEZONE),
                  id="morning_brief", misfire_grace_time=3 * 3600, coalesce=True)
    log.info("Scheduler started: brief daily at %02d:%02d %s", BRIEF_HOUR, BRIEF_MINUTE, TIMEZONE)
    sched.start()
