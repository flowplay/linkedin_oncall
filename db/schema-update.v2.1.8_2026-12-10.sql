-- -----------------------------------------------------
-- Update to Table `team_subscription`
-- -----------------------------------------------------

-- `team_subscription_team_id_fk_idx` duplicates `team_subscription_team_id_idx`.
-- MySQL warns that duplicate indexes are deprecated and will be disallowed.
SET @stmt = (
  SELECT IF(COUNT(*) > 0,
    'ALTER TABLE `team_subscription` DROP INDEX `team_subscription_team_id_fk_idx`',
    'DO 0')
  FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'team_subscription'
    AND index_name = 'team_subscription_team_id_fk_idx'
);
PREPARE update_stmt FROM @stmt;
EXECUTE update_stmt;
DEALLOCATE PREPARE update_stmt;
