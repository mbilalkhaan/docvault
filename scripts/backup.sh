#!/bin/bash
# DocVault daily backup
BACKUP_DIR=/opt/docvault/backups
DATE=$(date +%Y%m%d_%H%M)
mkdir -p $BACKUP_DIR

# Backup PostgreSQL
docker compose -f /opt/docvault/docker-compose.yml exec -T postgres pg_dump -U docvault docvault > $BACKUP_DIR/pg_$DATE.sql

# Keep only last 7 backups
ls -t $BACKUP_DIR/pg_*.sql | tail -n +8 | xargs -r rm

echo "[$DATE] Backup complete: $BACKUP_DIR/pg_$DATE.sql"
