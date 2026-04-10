#!/bin/bash
# Wait for Paperless to be healthy
echo 'Waiting for Paperless to be ready...'
for i in {1..30}; do
  if docker exec docvault-paperless-ngx-1 python3 manage.py shell -c 'print("ok")' 2>/dev/null | grep -q ok; then
    break
  fi
  sleep 2
done

# Read password from .env
PASS=$(grep '^PAPERLESS_ADMIN_PASSWORD=' /opt/docvault/.env | cut -d= -f2-)
if [ -z "$PASS" ]; then
  echo 'No PAPERLESS_ADMIN_PASSWORD in .env, skipping'
  exit 0
fi

# Force-sync the password
docker exec docvault-paperless-ngx-1 python3 manage.py shell -c "
from django.contrib.auth.models import User
u = User.objects.get(username='admin')
u.set_password('$PASS')
u.save()
print('Admin password synced from .env')
"
