"""Public presentation credits and provenance, reviewed against the project note.

Names and contributions follow the 2026-09-19 HackMD note. A contribution
credit does not imply that an integration is deployed or a formal partnership.
"""

PROJECT_NOTE = 'https://hackmd.io/@erikka22/rJYsKhsKMg'

TEAM = [
    {'name': name, 'role': role, 'url': PROJECT_NOTE}
    for name, role in (
        ('Sky Hong', 'CI / Infra'),
        ('PGpenguin72', 'UI Design'),
        ('Natsumi', 'Code for Japan Slack integration tracking'),
        ('Erika', 'Translation improvements'),
        ('aoi', 'Code for Japan Notion content'),
        ('boyce', 'Threads connection work'),
        ('Han', 'Bug fixes and Korean translation'),
        ('Seo hyun', 'Advising'),
    )
]

SOURCES = [
    {'name': 'g0v', 'detail': 'Public Slack archive', 'url': 'https://g0v-slack-archive.g0v.ronny.tw/', 'link': 'Browse the archive'},
    {'name': 'OCF', 'detail': 'Open Culture Foundation', 'url': 'https://ocf.tw/', 'link': 'Read the news'},
    {'name': 'Projects', 'detail': 'Community contributions', 'url': '/write?lang=EN', 'link': 'Share an update'},
]
