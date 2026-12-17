# Data Integrity Audit

- scripts/check_data_integrity.py checks duplicate order_id and session keys.
- Failed journal write logs critical warning.
- Restart/concurrent writes protected by file lock.