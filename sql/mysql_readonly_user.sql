-- Least-privilege read-only user for QueryGuard defense-in-depth.
-- Even if an AST guard were ever bypassed, MySQL itself blocks all writes and file ops.

CREATE USER IF NOT EXISTS 'queryguard_ro'@'%' IDENTIFIED BY 'readonly_pass_change_me';

GRANT SELECT ON commerce_ops.* TO 'queryguard_ro'@'%';
REVOKE ALL PRIVILEGES ON *.* FROM 'queryguard_ro'@'%';
GRANT SELECT ON commerce_ops.* TO 'queryguard_ro'@'%';

-- Optional: enforce max execution time on MySQL 8+ via account resource limits
ALTER USER 'queryguard_ro'@'%' WITH MAX_USER_CONNECTIONS 10;

FLUSH PRIVILEGES;
