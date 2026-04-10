#!/bin/bash
# Safety check: ensure the data disk is mounted before starting PostgreSQL
# The .mounted sentinel file only exists on the data disk, not root FS
if [ ! -f /opt/docvault/data/.mounted ]; then
  echo 'FATAL: Data disk not mounted at /opt/docvault/data! Aborting to prevent data loss.'
  echo 'Check: mount | grep /opt/docvault/data'
  exit 1
fi
echo 'Data disk verified: /opt/docvault/data is mounted'
exit 0
