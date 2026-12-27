"""rep0rter: an AI reporter covering civic technology in Taiwan.

Pipeline: collectors -> event store (SQLite) -> reporter (select + write)
-> publishers (Telegram, static site + RSS).
"""

__version__ = "0.2.0"
