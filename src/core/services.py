import telebot
from dataclasses import dataclass, field
from datetime import datetime

from core.backup import Backups
from core.config import Config
from core.db.storage import Storage
from core.i18n import Catalog
from core.registry import Registry
from core.version import Version


@dataclass
class Services:
    config: Config
    catalog: Catalog
    storage: Storage
    registry: Registry
    bot: telebot.TeleBot | None = None
    version: Version = field(default_factory=Version)
    started_at: datetime = field(default_factory=datetime.now)
    is_strict: bool = False
    backups: Backups = field(init=False)

    def __post_init__(self) -> None:
        self.backups = Backups(self.storage.database, self.config.database_file)
