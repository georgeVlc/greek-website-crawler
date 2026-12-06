"""Scrapy's shared, polite defaults for both discovery and sample auditing."""

import os
from greekcrawler.config import load_config

CONFIG = load_config()
BOT_NAME = "greekcrawler"
SPIDER_MODULES = ["greekcrawler.spiders"]
NEWSPIDER_MODULE = "greekcrawler.spiders"
USER_AGENT = os.getenv("HELLAS_USER_AGENT", CONFIG["project"]["user_agent"])
ROBOTSTXT_OBEY = True
COOKIES_ENABLED = False
TELNETCONSOLE_ENABLED = False
LOG_LEVEL = "INFO"
CONCURRENT_REQUESTS = int(CONFIG["crawl"]["concurrency"])
CONCURRENT_REQUESTS_PER_DOMAIN = 1
DOWNLOAD_DELAY = float(CONFIG["crawl"]["seconds_per_domain"])
DOWNLOAD_DELAY_JITTER = 0
DOWNLOAD_TIMEOUT = int(CONFIG["crawl"]["timeout_seconds"])
DOWNLOAD_MAXSIZE = int(float(CONFIG["crawl"]["max_response_mb"]) * 1024 * 1024)
RETRY_TIMES = int(CONFIG["crawl"]["max_retries"])
RETRY_HTTP_CODES = [500, 502, 503, 504, 522, 524]
REDIRECT_MAX_TIMES = 4
# Meta-refresh is an implicit redirect and could silently cross a worker boundary.
METAREFRESH_ENABLED = False
AUTOTHROTTLE_ENABLED = False
DEPTH_PRIORITY = 1

# all subdomains of one registered domain share the same request delay.
DOWNLOADER_MIDDLEWARES = {"greekcrawler.spiders.domain_slot.RegisteredDomainSlot": 90}
ITEM_PIPELINES = {"greekcrawler.storage.SQLitePipeline": 300}
