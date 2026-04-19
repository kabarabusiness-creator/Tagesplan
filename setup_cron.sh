#!/usr/bin/env bash
# Richtet den täglichen Cron-Job (08:00 Uhr Europe/Berlin) ein.
# Voraussetzung: .env ist befüllt, Google-Auth wurde bereits einmalig
#                mit `python3 tagesplan.py` im Browser abgeschlossen.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(which python3)"
LOG_DIR="$SCRIPT_DIR/logs"
LOG_FILE="$LOG_DIR/tagesplan.log"
CRON_MARKER="tagesplan.py"

# TZ=Europe/Berlin stellt sicher, dass der Job um 08:00 Berliner Zeit läuft,
# unabhängig von der Server-Zeitzone.
CRON_JOB="TZ=Europe/Berlin 0 8 * * * $PYTHON $SCRIPT_DIR/tagesplan.py >> $LOG_FILE 2>&1"

mkdir -p "$LOG_DIR"

# Vorhandenen Eintrag entfernen und neu setzen
(crontab -l 2>/dev/null | grep -v "$CRON_MARKER"; echo "$CRON_JOB") | crontab -

echo "✓ Cron-Job eingerichtet:"
echo "  $CRON_JOB"
echo ""
echo "Logs: $LOG_FILE"
echo ""
echo "Nächste Schritte falls noch nicht erledigt:"
echo "  1. cp .env.example .env && nano .env   (Zugangsdaten eintragen)"
echo "  2. Google credentials.json in dieses Verzeichnis legen"
echo "  3. python3 tagesplan.py                (einmalige Google-Browser-Auth)"
echo "  4. Danach läuft alles automatisch täglich um 08:00 Uhr (Europe/Berlin)."
