# Importing this package loads config.ini (see core/config.py). __main__.appInit() also calls it,
# so the config is read twice at startup; that is harmless.
from core.config import readOrCreateConfigFile
readOrCreateConfigFile()
