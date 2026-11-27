"""Setzt die Test-Datenbank, BEVOR app.database die Engine baut.

app.database erzeugt den Engine-Singleton beim Import. Ohne diese Datei
würden alle Tests gegen die persistente Datei-DB (data/brokershield.db)
laufen statt gegen eine frische In-Memory-DB.
"""

import os

os.environ.setdefault("BROKERSHIELD_DB", ":memory:")
